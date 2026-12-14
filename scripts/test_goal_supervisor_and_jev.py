import datetime as dt
import hashlib
import importlib.util
import json
import os
import time
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "team-lead" / "scripts"
SUPERVISOR = SCRIPTS / "goal-supervisor.py"
ROUTER = SCRIPTS / "jev-skill-router.py"
COMPACT = SCRIPTS / "jev-compact.py"
JEV_CLIENT = SCRIPTS / "jev_client.py"


def load_supervisor():
    spec = importlib.util.spec_from_file_location("goal_supervisor", SUPERVISOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_jev_client():
    spec = importlib.util.spec_from_file_location("jev_client", JEV_CLIENT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class GoalSupervisorAndJevTests(unittest.TestCase):
    def test_jev_falcon_only_skips_raven_fallback(self):
        jev_client = load_jev_client()
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"decision": "raven"}'
        with patch.object(jev_client, "_unittest_active", return_value=False), patch.object(
            jev_client, "_resolve_auth_token", return_value=("token", None)
        ), patch.dict(
            jev_client.os.environ,
            {
                "FALCON_BASE_URL": "http://127.0.0.1:19823",
                "RAVEN_BASE_URL": "http://127.0.0.1:7024",
            },
            clear=False,
        ), patch.object(jev_client.urllib.request, "urlopen", side_effect=OSError("offline")) as urlopen:
            result = jev_client.jev_decide("state", {}, falcon_only=True)
        self.assertIsNone(result)
        self.assertEqual(urlopen.call_count, 1)
        self.assertIn("127.0.0.1:19823", urlopen.call_args.args[0].full_url)

        with patch.object(jev_client, "_unittest_active", return_value=False), patch.object(
            jev_client, "_resolve_auth_token", return_value=("token", None)
        ), patch.dict(
            jev_client.os.environ,
            {
                "FALCON_BASE_URL": "http://127.0.0.1:19823",
                "RAVEN_BASE_URL": "http://127.0.0.1:7024",
            },
            clear=False,
        ), patch.object(
            jev_client.urllib.request, "urlopen", side_effect=[OSError("offline"), response]
        ) as urlopen:
            result = jev_client.jev_decide("state", {})
        self.assertEqual(result, {"decision": "raven"})
        self.assertEqual(urlopen.call_count, 2)
        self.assertIn("127.0.0.1:7024", urlopen.call_args.args[0].full_url)

    def test_jev_resolves_skill_keyed_falcon_source_key(self):
        jev_client = load_jev_client()
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            falcon_dir = home / ".config" / "falcon"
            falcon_dir.mkdir(parents=True)
            (falcon_dir / "source-keys.json").write_text(
                json.dumps({"team-lead": "flk_goal_task"}),
                encoding="utf-8",
            )
            with patch.object(jev_client.Path, "home", return_value=home), patch.dict(
                jev_client.os.environ,
                {
                    "FALCON_API_KEY": "",
                    "FALCON_SOURCE_KEY": "",
                    "JEV_API_KEY": "",
                },
                clear=False,
            ):
                self.assertEqual(
                    jev_client._resolve_auth_token("http://127.0.0.1:19823"),
                    ("flk_goal_task", "flk_goal_task"),
                )
            (falcon_dir / "source-keys.json").write_text(
                json.dumps({"goal-task": "flk_legacy_goal_task", "deep-research": "flk_research"}),
                encoding="utf-8",
            )
            with patch.object(jev_client.Path, "home", return_value=home), patch.dict(
                jev_client.os.environ,
                {
                    "FALCON_API_KEY": "",
                    "FALCON_SOURCE_KEY": "",
                    "JEV_API_KEY": "",
                },
                clear=False,
            ):
                self.assertEqual(
                    jev_client._resolve_auth_token("http://127.0.0.1:19823", agent_role="team-lead"),
                    ("flk_legacy_goal_task", "flk_legacy_goal_task"),
                )
                self.assertEqual(
                    jev_client._resolve_auth_token("http://127.0.0.1:19823", agent_role="personal-m2-assistant"),
                    ("flk_legacy_goal_task", "flk_legacy_goal_task"),
                )
                self.assertEqual(
                    jev_client._resolve_auth_token("http://127.0.0.1:19823", agent_role="knowledge-digest"),
                    ("flk_research", "flk_research"),
                )
            helper_path = ROOT / "skills" / "deep-research" / "scripts" / "jev_research_helper.py"
            helper_spec = importlib.util.spec_from_file_location("jev_research_helper", helper_path)
            helper_mod = importlib.util.module_from_spec(helper_spec)
            helper_spec.loader.exec_module(helper_mod)
            retro_path = ROOT / "skills" / "retro-loop" / "scripts" / "retro_story_engine.py"
            retro_spec = importlib.util.spec_from_file_location("retro_story_engine", retro_path)
            retro_mod = importlib.util.module_from_spec(retro_spec)
            retro_spec.loader.exec_module(retro_mod)
            with patch.object(helper_mod.Path, "home", return_value=home), patch.object(
                retro_mod.Path, "home", return_value=home
            ), patch.dict(
                helper_mod.os.environ, {"FALCON_SOURCE_KEY": "", "FALCON_API_KEY": "", "JEV_API_KEY": ""}, clear=False
            ):
                self.assertEqual(helper_mod._resolve_falcon_source_key(), "flk_research")
                self.assertEqual(retro_mod._resolve_falcon_source_key("retro-loop"), "flk_legacy_goal_task")

    def test_native_questions_normalize_number_and_score_defaults(self):
        jev_client = load_jev_client()
        formatted = jev_client._native_questions({
            "probability": {"type": "number"},
            "urgency": {"type": "score"},
            "explicit": {"type": "score", "criteria": ["a", "b"]},
        })
        self.assertEqual(formatted["probability"]["type"], "noul")
        self.assertEqual(formatted["urgency"]["criteria"], ["none", "low", "medium", "high"])
        self.assertEqual(formatted["explicit"]["criteria"], ["a", "b"])

    def test_sync_falcon_source_keys_is_idempotent_and_secure(self):
        jev_client = load_jev_client()
        skills = jev_client.FALCON_SKILL_SOURCES
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            db = root / "falcon.sqlite"
            config = root / "config"
            connection = sqlite3.connect(db)
            connection.executescript("""
                CREATE TABLE upstream_profiles (id TEXT PRIMARY KEY, name TEXT NOT NULL, base_url TEXT NOT NULL, default_model TEXT NOT NULL, revision INTEGER NOT NULL, credential_id TEXT NOT NULL, enabled INTEGER NOT NULL);
                CREATE TABLE sources (id TEXT PRIMARY KEY, name TEXT NOT NULL, profile_id TEXT NOT NULL, enabled INTEGER NOT NULL, archived INTEGER NOT NULL, created_at REAL NOT NULL);
                CREATE TABLE source_keys (id TEXT PRIMARY KEY, source_id TEXT NOT NULL, digest BLOB NOT NULL, suffix TEXT NOT NULL, created_at REAL NOT NULL, revoked_at REAL);
                INSERT INTO upstream_profiles VALUES ('profile', 'Local Raven', 'http://localhost', 'model', 1, 'credential', 1);
            """)
            connection.close()
            first = jev_client.sync_falcon_source_keys(db, config)
            second = jev_client.sync_falcon_source_keys(db, config)
            data = json.loads((config / "source-keys.json").read_text())
            connection = sqlite3.connect(db)
            matched = 0
            for name in skills:
                source_id = connection.execute("SELECT id FROM sources WHERE name = ?", (name,)).fetchone()[0]
                digest = hashlib.sha256(data[name].encode()).digest()
                matched += int(bool(connection.execute("SELECT 1 FROM source_keys WHERE source_id = ? AND revoked_at IS NULL AND digest = ?", (source_id, digest)).fetchone()))
            self.assertEqual(first["source_count"], 10)
            self.assertEqual(second["created_sources"], 0)
            connection.close()
            self.assertEqual(second["issued_keys"], 0)
            self.assertEqual(matched, 10)
            self.assertEqual((config / "source-keys.json").stat().st_mode & 0o777, 0o600)

    def test_mode_resolution_and_watchdog(self):
        supervisor = load_supervisor()
        self.assertEqual(supervisor.resolve_supervisor_mode("off"), "off")
        self.assertEqual(
            supervisor.evaluate_stuck_loop("writer", "writer", "error\nerror\nerror"),
            {
                "type": "STUCK_LOOP", "goal_id": "", "agent": "writer", "role": "writer",
                "repeating_prob": 1.0, "progress_prob": 0.0,
            },
        )
        boundary = supervisor.evaluate_stuck_loop(
            "writer", "writer", "", jev_override={"violating_role_boundary": {"noul": 0.9}}
        )
        self.assertEqual(boundary["type"], "BOUNDARY_VIOLATION")

    def test_scan_modes_and_status_check(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            goal = root / "goal-a"
            (goal / "receipts").mkdir(parents=True)
            (goal / "ledger.md").write_text(
                "# Goal: goal-a\n- Owner: owner | 协调者 bot: flower\n"
                "- TL: goal-a-goal-tl-r1\n"
                "2026-11-05T00:00:00Z | EVT=NEED_GO | id=E1 | note=Approve change\n",
                encoding="utf-8",
            )
            agents = root / "agents.json"
            agents.write_text(json.dumps({"agents": [{
                "name": "goal-a-writer-r1", "agent_status": "blocked", "cwd": str(goal)
            }]}), encoding="utf-8")
            command = [str(SUPERVISOR), "scan", "--handoff-root", str(root),
                       "--herdr-json", str(agents), "--mode", "observe", "--json"]
            result = json.loads(subprocess.run(command, capture_output=True, text=True, check=True).stdout)
            self.assertEqual(result["mode"], "observe")
            self.assertEqual(result["anomalies"][0]["decision"], "observe (would accept)")
            self.assertFalse(list((goal / "alerts").glob("*")) if (goal / "alerts").exists() else [])
            auto = subprocess.run(
                [str(SUPERVISOR), "scan", "--handoff-root", str(root),
                 "--herdr-json", str(agents), "--mode", "observe", "--write-alerts", "--json"],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(json.loads(auto.stdout)["mode"], "observe")
            self.assertFalse((goal / "alerts").exists())
            check = subprocess.run(
                [str(SUPERVISOR), "status", "--handoff-root", str(root),
                 "--herdr-json", str(agents), "--check", "--json"],
                capture_output=True, text=True,
            )
            self.assertEqual(check.returncode, 1)
            status = json.loads(check.stdout)
            self.assertEqual(status["needs_a_person"][0]["action"], "decision")
            self.assertEqual(status["needs_a_person"][0]["summary"], "Approve change")
            observed = json.loads(subprocess.run(
                [str(SUPERVISOR), "observe", "--handoff-dir", str(goal),
                 "--herdr-json", str(agents), "--json"],
                capture_output=True, text=True, check=True,
            ).stdout)
            self.assertEqual(observed["goal_id"], "goal-a")

    def _receipt_fixture(self, root, supervisor, age=35, tl_status="idle", leaf_status="done", visible=""):
        goal = root / "goal-a"
        (goal / "receipts").mkdir(parents=True)
        ledger = goal / "ledger.md"
        ledger.write_text("# Goal: goal-a\n- Owner: alice | 协调者 bot: bob\n- TL: goal-a-goal-tl-r1\n## Events\n2026-11-05T00:00:00Z | EVT=START\n", encoding="utf-8")
        now = supervisor.parse_time("2026-11-05T00:01:00Z")
        receipt = goal / "receipts" / "TK1-writer-r1.md"
        receipt.write_text("Role: Writer\n", encoding="utf-8")
        os.utime(receipt, (now.timestamp() - age, now.timestamp() - age))
        agents = root / "agents.json"
        agents.write_text(json.dumps({"agents": [
            {"name": "goal-a-goal-tl-r1", "agent_status": tl_status, "visible": visible, "cwd": str(goal)},
            {"name": "goal-a-tk1-writer-r1", "agent_status": leaf_status, "cwd": str(goal)},
        ]}), encoding="utf-8")
        args = supervisor.argparse.Namespace(handoff_dir=str(goal), herdr_json=str(agents), now=now.isoformat(),
            mode="auto", write_alerts=False, receipt_grace_sec=None, interval=30, max_wait=240,
            auto_unblock=True, auto_nudge_tl=False, dry_run=False, max_workers=3)
        return goal, args, now

    def test_unacknowledged_receipts_match_events_tasks_reviews_and_round_age(self):
        supervisor = load_supervisor()
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            goal, _, now = self._receipt_fixture(Path(temp), supervisor)
            receipt = goal / "receipts" / "TK1-writer-r1.md"
            mtime = receipt.stat().st_mtime
            timestamp = dt.datetime.fromtimestamp(mtime, dt.timezone.utc).isoformat()
            older = dt.datetime.fromtimestamp(mtime - 10, dt.timezone.utc).isoformat()
            cases = [
                ("TK1-writer-r1.md", f"{timestamp} | EVT=DONE | task=tk1", []),
                ("T1-r10.md", f"{timestamp} | EVT=TASK_DONE | task=T1", []),
                ("T2-r1.md", f"{timestamp} | EVT=DONE | task=TK2", ["T2-r1.md"]),
                ("goal-a-t1-writer-r1.md", f"{timestamp} | EVT=DONE | task=T1", []),
                ("TK2-reviewer-r1.md", f"{timestamp} | EVT=REVIEW_PASS | task=TK2", []),
                ("TK2-writer-r1.md", f"{timestamp} | EVT=REVIEW_PASS | task=TK2", ["TK2-writer-r1.md"]),
                ("REVIEW-r1.md", f"{timestamp} | EVT=REVIEW_PASS", []),
                ("review-r1.md", f"{timestamp} | EVT=REVIEW_PASS | task=TK1", ["review-r1.md"]),
                ("goal-a-reviewer-r1.md", f"{timestamp} | EVT=REVIEW_PASS", []),
                ("goal-a-rev-r1.md", f"{timestamp} | EVT=REVIEW_PASS", []),
                ("TK1-writer-r2.md", f"{older} | EVT=DONE | task=TK1", ["TK1-writer-r2.md"]),
            ]
            for filename, event, expected in cases:
                with self.subTest(filename=filename):
                    renamed = receipt.with_name(filename)
                    receipt.rename(renamed)
                    receipt = renamed
                    for prefix in ("", "## Events\n"):
                        self.assertEqual(supervisor._unacknowledged_receipts(goal, prefix + event, now=now), expected)
            receipt.rename(receipt.with_name("TK1-writer-r1.md"))
            receipt = receipt.with_name("TK1-writer-r1.md")
            for terminal in ("GOAL_DONE", "GOAL_SUPERSEDED"):
                self.assertEqual(supervisor._unacknowledged_receipts(goal, f"## Events\nEVT={terminal}", now=now), [])
            for event in (
                f"{older} | EVT=DONE | ref=handoff/goal-a/receipts/{receipt.name}",
                f"## Events\nEVT=ACK | ref=receipts/{receipt.name}",
            ):
                self.assertEqual(supervisor._unacknowledged_receipts(goal, event, now=now), [])
            table = f"## Tasks\n| TK1 | {timestamp} | EVT=DONE | task=TK1 | ref={receipt.name} |\n"
            self.assertEqual(supervisor._unacknowledged_receipts(goal, table, now=now), [receipt.name])
            prose = f"Mention EVT=GOAL_DONE and {receipt.name} outside events.\n"
            self.assertEqual(supervisor._unacknowledged_receipts(goal, prose, now=now), [receipt.name])
            os.utime(receipt, (mtime + 0.9, mtime + 0.9))
            self.assertEqual(supervisor._unacknowledged_receipts(goal, f"{timestamp} | EVT=DONE | task=TK1", now=now.timestamp()), [])
            os.utime(receipt, (now.timestamp() - 5, now.timestamp() - 5))
            self.assertEqual(supervisor._unacknowledged_receipts(goal, "", now=now), [])
            self.assertEqual(supervisor._unacknowledged_receipts(goal, "", min_age_sec=5, now=now), [receipt.name])
            (goal / "receipts" / "directory.md").mkdir()
            (goal / "receipts" / "unsafe.md").symlink_to(goal / "ledger.md")
            self.assertEqual(supervisor._unacknowledged_receipts(goal, "", now=now), [])
            self.assertEqual(supervisor._unacknowledged_receipts(goal / "missing", "", now=now), [])
            os.utime(receipt, (mtime, mtime))
            second = receipt.with_name("REVIEW-r1.md")
            second.write_text("Role: Reviewer\n", encoding="utf-8")
            os.utime(second, (mtime, mtime))
            with patch.object(supervisor.time, "time", return_value=now.timestamp()):
                self.assertEqual(supervisor._unacknowledged_receipts(goal, ""), [second.name, receipt.name])
            (goal / "linked").mkdir()
            (goal / "linked" / "receipts").symlink_to(goal / "receipts", target_is_directory=True)
            self.assertEqual(supervisor._unacknowledged_receipts(goal / "linked", "", now=now), [])

    def test_scan_status_and_watch_fast_return_for_mature_idle_or_done_tl(self):
        supervisor = load_supervisor()
        for tl_status in ("idle", "done"):
            with self.subTest(tl_status=tl_status), tempfile.TemporaryDirectory(dir=ROOT) as temp:
                goal, args, _ = self._receipt_fixture(Path(temp), supervisor, tl_status=tl_status)
                anomaly = supervisor.scan(args)["anomalies"][0]
                self.assertEqual(anomaly["type"], "UNACKNOWLEDGED_RECEIPT_IDLE_TL")
                self.assertEqual(anomaly["kind"], anomaly["type"])
                self.assertEqual(anomaly["tl_status"], tl_status)
                self.assertEqual(anomaly["unacknowledged_receipts"], ["TK1-writer-r1.md"])
                self.assertIn("wake/nudge idle TL", anomaly["recovery_hint"])
                with patch.object(supervisor, "check_operator_policy_compatibility", return_value={"compatible": True}):
                    attention = supervisor.status(args)["needs_a_person"][0]
                self.assertEqual(attention["action"], "stale")
                self.assertIn("TK1-writer-r1.md", attention["summary"])
                for mode, auto_unblock in (("auto", True), ("auto", False), ("observe", False)):
                    args.mode, args.auto_unblock = mode, auto_unblock
                    started = time.monotonic()
                    with patch.object(supervisor.time, "sleep") as sleep, patch.object(supervisor, "send_unblock_enter") as send:
                        result = supervisor.watch(args)
                    self.assertLess(time.monotonic() - started, 1.0)
                    sleep.assert_not_called()
                    send.assert_not_called()
                    self.assertEqual(result["reason"], anomaly["type"])
                    self.assertEqual(result["tl_status"], tl_status)
                    self.assertEqual(result["unacknowledged_receipts"], ["TK1-writer-r1.md"])
                args.mode, args.auto_unblock, args.auto_nudge_tl = "auto", True, True
                for dry_run in (False, True):
                    args.dry_run = dry_run
                    with patch.object(supervisor, "send_unblock_enter", return_value=True) as send:
                        result = supervisor.watch(args)
                    send.assert_called_once_with("goal-a-goal-tl-r1", dry_run=dry_run)
                    self.assertTrue(result["nudged_tl"])
                args.auto_nudge_tl = False
                ledger = goal / "ledger.md"
                original = ledger.read_text()
                for event in ("EVT=DONE | ref=handoff/goal-a/receipts/TK1-writer-r1.md", "EVT=TASK_DONE | task=TK1", "EVT=GOAL_DONE"):
                    ledger.write_text(original + f"2026-11-05T00:00:50Z | {event}\n", encoding="utf-8")
                    self.assertEqual(supervisor.scan(args)["anomalies"], [])
                    with patch.object(supervisor.time, "sleep"):
                        result = supervisor.watch(args)
                    self.assertEqual(result["reason"], "GOAL_DONE" if event == "EVT=GOAL_DONE" else "TL_IDLE_OR_DONE")

    def test_receipt_grace_and_active_workers_suppress_premature_fastwake(self):
        supervisor = load_supervisor()
        for age, leaf_status, visible, expected in (
            (5, "done", "", "TL_IDLE_OR_DONE"),
            (20, "done", "", "UNACKNOWLEDGED_RECEIPT_IDLE_TL"),
            (35, "working", "", "WATCH_SLICE_TIMEOUT"),
            (35, "done", "○ Thinking · ctrl+c interrupt", "WATCH_SLICE_TIMEOUT"),
        ):
            with self.subTest(age=age, leaf=leaf_status, visible=visible), tempfile.TemporaryDirectory(dir=ROOT) as temp:
                goal, args, _ = self._receipt_fixture(Path(temp), supervisor, age=age, leaf_status=leaf_status, visible=visible)
                if age < 30 or leaf_status == "working":
                    self.assertEqual(supervisor.scan(args)["anomalies"], [])
                with patch.object(supervisor.time, "sleep"), patch.object(supervisor, "send_unblock_enter") as send:
                    if expected == "WATCH_SLICE_TIMEOUT":
                        with patch.object(supervisor.time, "monotonic", side_effect=[0, 241]):
                            result = supervisor.watch(args)
                    else:
                        result = supervisor.watch(args)
                self.assertEqual(result["reason"], expected)
                send.assert_not_called()
                if age == 20:
                    args.receipt_grace_sec = 10
                    self.assertEqual(supervisor.scan(args)["anomalies"][0]["type"], expected)
                    args.receipt_grace_sec = 25
                    with patch.object(supervisor.time, "sleep"):
                        self.assertEqual(supervisor.watch(args)["reason"], "TL_IDLE_OR_DONE")
                if age == 35 and leaf_status == "done":
                    args.herdr_json = None
                    agents = json.loads((Path(temp) / "agents.json").read_text())["agents"]
                    with patch.object(supervisor, "load_agents", return_value=agents), patch.object(supervisor, "read_visible_from_herdr", return_value=visible), patch.object(supervisor.time, "monotonic", side_effect=[0, 241]):
                        self.assertEqual(supervisor.watch(args)["reason"], "WATCH_SLICE_TIMEOUT")

    def test_receipt_cache_invalidation_and_blocked_agent_priority(self):
        supervisor = load_supervisor()
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            root = Path(temp)
            goal, args, now = self._receipt_fixture(root, supervisor)
            receipt = goal / "receipts" / "TK1-writer-r1.md"
            receipt.unlink()
            cache = root / "supervisor-cache.json"
            env = {**os.environ, "GOAL_SUPERVISOR_CACHE_PATH": str(cache)}
            for command in ("scan", "status"):
                cli = [sys.executable, str(SUPERVISOR), command, "--handoff-dir", str(goal), "--herdr-json", args.herdr_json, "--receipt-grace-sec", "0", "--json"]
                if command == "status":
                    cli.append("--check")
                before = subprocess.run(cli, env=env, capture_output=True, text=True, check=True)
                self.assertTrue(json.loads(before.stdout)["healthy"])
                receipt.write_text("Role: Writer\n", encoding="utf-8")
                os.utime(receipt, (now.timestamp() - 35, now.timestamp() - 35))
                after = subprocess.run(cli, env=env, capture_output=True, text=True)
                self.assertEqual(after.returncode, 1 if command == "status" else 0)
                self.assertFalse(json.loads(after.stdout)["healthy"])
                receipt.unlink()
            receipt.write_text("Role: Writer\n", encoding="utf-8")
            os.utime(receipt, (now.timestamp() - 35, now.timestamp() - 35))
            agents = json.loads((root / "agents.json").read_text())
            agents["agents"][1].update(agent_status="blocked", visible="Which architecture option do you prefer?")
            (root / "agents.json").write_text(json.dumps(agents), encoding="utf-8")
            args.auto_nudge_tl = True
            with patch.object(supervisor, "send_unblock_enter") as send:
                result = supervisor.watch(args)
            self.assertEqual(result["reason"], "ANOMALY")
            send.assert_not_called()
            agents["agents"][1]["visible"] = "Allow path access to /Volumes/SSD/handoff/goal-a?\n1. Yes"
            (root / "agents.json").write_text(json.dumps(agents), encoding="utf-8")
            with patch.object(supervisor, "send_unblock_enter", return_value=True) as send, patch.object(supervisor.time, "sleep") as sleep:
                result = supervisor.watch(args)
            sleep.assert_not_called()
            self.assertEqual(result["reason"], "UNACKNOWLEDGED_RECEIPT_IDLE_TL")
            self.assertEqual(send.call_args_list[0].args, ("goal-a-tk1-writer-r1",))
            self.assertTrue(result["auto_unblocked"])
            self.assertTrue(result["nudged_tl"])

    def test_notify_bridge_off_short_circuits(self):
        result = subprocess.run(
            [str(SUPERVISOR), "notify-bridge", "--mode", "off", "--json"],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(json.loads(result.stdout), {
            "agent": "", "alert_path": "", "decision": "off (skipped)",
            "goal": "", "mode": "off", "status": "", "would_accept": False,
            "written": False,
        })

    def test_status_review_when_queue_drained(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            goal = root / "goal-a"
            goal.mkdir()
            (goal / "ledger.md").write_text(
                "2026-11-05T00:00:00Z | EVT=START | id=E1\n",
                encoding="utf-8",
            )
            (goal / "queue.json").write_text(
                json.dumps({"tasks": [{"task_id": "tk1", "status": "done"}]}),
                encoding="utf-8",
            )
            result = subprocess.run(
                [str(SUPERVISOR), "status", "--handoff-root", str(root), "--json"],
                capture_output=True, text=True, check=True,
            )
            status = json.loads(result.stdout)
            self.assertEqual(status["needs_a_person"][0]["action"], "review")

    def test_compact_uses_per_block_mock_lookup(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "archive"
            blocks = [
                {"id": "keep", "turn": 1, "text": "ordinary output"},
                {"id": "drop", "turn": 2, "text": "active.py:12"},
            ]
            mock = {
                "keep": {
                    "q_contains_active_anchor": {"noul": 1.0},
                    "q_superseded_by_later_edit": {"noul": 0.0},
                },
                "drop": {
                    "q_contains_active_anchor": {"noul": 0.0},
                    "q_superseded_by_later_edit": {"noul": 1.0},
                },
            }
            result = subprocess.run(
                [str(COMPACT), "--input-json", json.dumps(blocks),
                 "--archive-dir", str(archive), "--keep-recent", "0",
                 "--mock-jev-json", json.dumps(mock), "--json"],
                capture_output=True, text=True, check=True,
            )
            compacted = json.loads(result.stdout)
            self.assertEqual(compacted[0]["action"], "keep")
            self.assertEqual(compacted[1]["action"], "drop")

    def test_router_truth_table_and_offline_fallback(self):
        def run(mock, title="Chart task", paths="Sources/Chart.swift"):
            result = subprocess.run(
                [str(ROUTER), "--title", title, "--paths", paths,
                 "--mock-jev-json", json.dumps(mock), "--json"],
                capture_output=True, text=True, check=True,
            )
            return json.loads(result.stdout)

        self.assertEqual(run({"needs_specialist_skill": {"noul": 0.2}})["selected_skills"], [])
        selected = run({
            "needs_specialist_skill": {"noul": 0.9},
            "primary_skill": {"choice": "guide-swiftui-charts", "confidence": 0.8},
            "companion_my-designer": {"noul": 0.9},
            "companion_motion-studio": {"noul": 0.9},
        })
        self.assertEqual(len(selected["selected_skills"]), 2)
        offline = subprocess.run(
            [str(ROUTER), "--title", "Chart task", "--paths", "Sources/Chart.swift", "--json"],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(json.loads(offline.stdout)["decision_source"], "deterministic_fallback")

    def test_compact_lossless_keep_and_archive_drop(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "archive"
            blocks = [
                {"id": "keep", "turn": 1, "tool": "bash", "text": "src/main.py:41\n5d14085"},
                {"id": "drop", "turn": 2, "tool": "bash", "text": "ordinary output"},
                {"id": "recent", "turn": 3, "tool": "bash", "text": "latest"},
            ]
            result = subprocess.run(
                [str(COMPACT), "--input-json", json.dumps(blocks), "--archive-dir", str(archive),
                 "--keep-recent", "1", "--json"],
                capture_output=True, text=True, check=True,
            )
            compacted = json.loads(result.stdout)
            self.assertEqual(compacted[0]["text"], blocks[0]["text"])
            self.assertEqual(compacted[0]["action"], "keep")
            self.assertEqual(compacted[1]["action"], "drop")
            self.assertTrue((archive / "turn-2-drop.log").read_text() == blocks[1]["text"])
            self.assertEqual(compacted[2]["action"], "keep_recent")

    def test_empty_events_ledger_tracked_and_watch_wakes_on_tl_idle_or_done(self):
        supervisor = load_supervisor()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            goal = root / "fresh-goal"
            goal.mkdir(parents=True)
            (goal / "ledger.md").write_text(
                "# Goal: fresh-goal\n- Owner: tianpei\n- TL: fresh-goal-goal-tl-r1\n",
                encoding="utf-8",
            )
            meta = supervisor.goal_metadata(root)
            self.assertEqual([item["name"] for item in meta], ["fresh-goal"])
            self.assertEqual(meta[0]["tl_name"], "fresh-goal-goal-tl-r1")

            agents_file = root / "agents.json"
            calls = []
            def fake_load_agents(_path):
                calls.append(1)
                if len(calls) == 1:
                    return [{"name": "fresh-goal-goal-tl-r1", "agent_status": "working", "cwd": str(goal)}]
                return [{"name": "fresh-goal-goal-tl-r1", "agent_status": "done", "cwd": str(goal)}]

            with patch.object(supervisor, "load_agents", side_effect=fake_load_agents), patch.object(
                supervisor.time, "sleep", return_value=None
            ):
                args = supervisor.argparse.Namespace(
                    handoff_dir=str(goal),
                    interval=1,
                    max_wait=30,
                    herdr_json=str(agents_file),
                    write_alerts=False,
                    mode="observe",
                    json=True,
                )
                watch_res = supervisor.watch(args)
            self.assertEqual(watch_res["reason"], "TL_IDLE_OR_DONE")
            self.assertEqual(watch_res["tl"], "fresh-goal-goal-tl-r1")
            self.assertEqual(watch_res["tl_status"], "done")
            self.assertEqual(watch_res["events"], 0)

    def test_watch_wakes_for_unresolved_decision_and_ignores_closed_event(self):
        supervisor = load_supervisor()
        with tempfile.TemporaryDirectory() as temp:
            goal = Path(temp) / "decision-goal"
            goal.mkdir(parents=True)
            ledger = goal / "ledger.md"
            ledger.write_text(
                "# Goal: decision-goal\n- TL: decision-goal-goal-tl-r1\n"
                "2026-11-12T00:00:00Z | EVT=NEED_GO | id=E7 | note=Approve change\n",
                encoding="utf-8",
            )
            args = supervisor.argparse.Namespace(
                handoff_dir=str(goal), interval=1, max_wait=1, herdr_json=None,
                write_alerts=False, mode="observe", json=True,
            )
            open_result = supervisor.watch(args)
            self.assertEqual(open_result["reason"], "NEED_DECISION")
            self.assertEqual(open_result["unresolved_events"][0]["event_id"], "E7")

            for close_event in ("RESOLVED", "ACK"):
                with self.subTest(close_event=close_event):
                    ledger.write_text(
                        "# Goal: decision-goal\n- TL: decision-goal-goal-tl-r1\n"
                        "2026-11-12T00:00:00Z | EVT=NEED_GO | id=E7 | note=Approve change\n"
                        f"2026-11-12T00:01:00Z | EVT={close_event} | id=E7\n",
                        encoding="utf-8",
                    )
                    with patch.object(supervisor, "scan", return_value={"anomalies": []}), patch.object(
                        supervisor, "load_agents", return_value=[]
                    ), patch.object(supervisor.time, "monotonic", side_effect=[0, 2]), patch.object(
                        supervisor.time, "sleep", return_value=None
                    ):
                        closed_result = supervisor.watch(args)
                    self.assertEqual(closed_result["reason"], "WATCH_SLICE_TIMEOUT")

    def test_watch_ignores_idle_status_while_visible_copilot_is_working(self):
        supervisor = load_supervisor()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            goal = root / "copilot-goal"
            goal.mkdir(parents=True)
            (goal / "ledger.md").write_text(
                "# Goal: copilot-goal\n- Owner: tianpei\n- TL: copilot-goal-goal-tl-r1\n",
                encoding="utf-8",
            )
            calls = []

            def fake_load_agents(_path):
                calls.append(1)
                status = "idle" if len(calls) <= 2 else "done"
                return [{
                    "name": "copilot-goal-goal-tl-r1",
                    "agent_status": status,
                    "cwd": str(goal),
                }]

            visible_calls = []
            def fake_read_visible(_name):
                visible_calls.append(1)
                return "○ Working · ctrl+c interrupt" if len(visible_calls) == 1 else ""

            with patch.object(supervisor, "scan", return_value={"anomalies": []}), patch.object(
                supervisor, "load_agents", side_effect=fake_load_agents
            ), patch.object(supervisor, "read_visible_from_herdr", side_effect=fake_read_visible), patch.object(
                supervisor.time, "sleep", return_value=None
            ):
                args = supervisor.argparse.Namespace(
                    handoff_dir=str(goal),
                    interval=1,
                    max_wait=30,
                    herdr_json=None,
                    write_alerts=False,
                    mode="observe",
                    json=True,
                )
                watch_res = supervisor.watch(args)

            self.assertEqual(watch_res["reason"], "TL_IDLE_OR_DONE")
            self.assertEqual(watch_res["tl_status"], "done")
            self.assertGreaterEqual(len(calls), 3)
            self.assertGreaterEqual(len(visible_calls), 2)

    def test_operator_policy_compatibility_and_default_upgrade_diff(self):
        supervisor = load_supervisor()
        default_res = supervisor.check_operator_policy_compatibility()
        self.assertTrue(default_res["ok"])
        self.assertTrue(default_res["compatible"])
        self.assertEqual(
            default_res["slots"],
            ["communication", "ticket_scope", "delivery_requirements"],
        )
        self.assertEqual(default_res["missing_slots"], [])
        self.assertEqual(default_res["type_mismatches"], [])

        cli_res = subprocess.run(
            [str(SUPERVISOR), "check-operator-policy", "--json"],
            capture_output=True,
            text=True,
            check=True,
        )
        cli_payload = json.loads(cli_res.stdout)
        self.assertTrue(cli_payload["compatible"])

        with tempfile.TemporaryDirectory() as temp:
            custom_policy_path = Path(temp) / "operator-policy.json"
            # Simulate user personal overrides + an upgraded system template with a new default key
            custom_policy = {
                "schema_version": 1,
                "policy_id": "personal-policy",
                "communication": {
                    "language": "en-US",
                    "style": "concise_direct",
                    "max_summary_lines": 10,
                    "agent_signature": "Custom-TL",
                    "mention_handle": "@lee",
                },
                "ticket_scope": {
                    "auto_ruling_allowed_for_non_redline": True,
                    "pause_on_redlines": ["core_goal_change"],
                    "max_inline_files": 2,
                    "explorer_noise_file_threshold": 6,
                },
                "delivery_requirements": {
                    "commit_coauthor_trailer": "Co-authored-by: Custom <custom@example.com>",
                    "require_cross_vendor_review": True,
                    "require_r10_receipt": True,
                    "auto_merge_when_checks_green": False,
                    "clean_worktree_on_merge": True,
                    "close_workspace_on_goal_done": True,
                },
            }
            custom_policy_path.write_text(json.dumps(custom_policy), encoding="utf-8")
            diff_res = supervisor.check_operator_policy_compatibility(policy_path=custom_policy_path)
            self.assertTrue(diff_res["compatible"])
            self.assertIn("foreground_command_max_seconds", diff_res["missing_keys"]["ticket_scope"])
            self.assertEqual(diff_res["custom_overrides"]["communication"]["language"], "en-US")
            self.assertEqual(
                diff_res["merged_policy"]["ticket_scope"]["foreground_command_max_seconds"],
                5,
            )
            self.assertEqual(diff_res["merged_policy"]["communication"]["language"], "en-US")

            # Incompatible policy with missing slot and type mismatch fails check-operator-policy
            broken_policy_path = Path(temp) / "broken-policy.json"
            broken_policy_path.write_text(
                json.dumps({
                    "schema_version": "bad",
                    "communication": {"language": "zh-CN", "max_summary_lines": "fifteen"},
                    "ticket_scope": {},
                }),
                encoding="utf-8",
            )
            broken_cli = subprocess.run(
                [str(SUPERVISOR), "check-operator-policy", "--policy-file", str(broken_policy_path), "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(broken_cli.returncode, 1)
            broken_payload = json.loads(broken_cli.stdout)
            self.assertFalse(broken_payload["compatible"])
            self.assertIn("delivery_requirements", broken_payload["missing_slots"])
            self.assertTrue(any(m["path"] == "communication.max_summary_lines" for m in broken_payload["type_mismatches"]))

    def test_eval_target_and_queue_supervisor_checkpoints(self):
        skill_contract = ROOT / "skills" / "skill-contract" / "scripts" / "skill_contract.py"
        goal_queue = SCRIPTS / "goal-queue.py"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            handoff = root / "handoff" / "demo-goal"
            worktree = root / "wt"
            (handoff / "receipts").mkdir(parents=True)
            worktree.mkdir(parents=True)
            (handoff / "ledger.md").write_text(
                "# Goal: demo-goal\n- TL: demo-goal-goal-tl-r1\n"
                "2026-11-16T08:00:00Z | EVT=READY | id=E1\n"
                "2026-11-16T08:05:00Z | EVT=GOAL_DONE | id=E2\n",
                encoding="utf-8",
            )
            (handoff / "spec.md").write_text("# Spec\nUse my-designer for SwiftUI.\n", encoding="utf-8")
            # 1) Subtractive design.md missing Negative Assertions and concrete Obsolete Test Manifest must fail spec phase
            (handoff / "design.md").write_text(
                "# Design\n底部只保留两个按钮，去掉灰色遮罩。\n\n## Obsolete Test Manifest\n- 无破坏性旧单测删除\n",
                encoding="utf-8",
            )
            bad_spec_eval = subprocess.run(
                [
                    sys.executable,
                    str(skill_contract),
                    "eval-target",
                    "--skills",
                    "auto",
                    "--phase",
                    "spec",
                    "--handoff-dir",
                    str(handoff),
                    "--strict",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_spec_eval.returncode, 1)
            bad_spec_payload = json.loads(bad_spec_eval.stdout)
            self.assertFalse(bad_spec_payload["ok"])
            self.assertIn("my-designer", bad_spec_payload["skill_eval_summary"]["triggered_skills"])
            self.assertIn("my-designer:EV-013", bad_spec_payload["skill_eval_summary"]["executed_case_ids"])
            self.assertGreaterEqual(bad_spec_payload["skill_eval_summary"]["caught"], 1)

            # Checkpoint A: goal-queue.py ack-spec blocks when design.md fails spec eval-target
            blocked_ack = subprocess.run(
                [sys.executable, str(goal_queue), "ack-spec", "--handoff-dir", str(handoff)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(blocked_ack.returncode, 0)
            self.assertIn("SUBTRACTIVE_MISSING_NEGATIVE_ASSERTIONS", blocked_ack.stderr)

            # 2) Fix design.md with Negative Assertions + concrete Obsolete Test Manifest -> ack-spec passes
            (handoff / "design.md").write_text(
                "# Design\n底部只保留两个按钮，去掉灰色遮罩。\n\n"
                "## Negative DOM/View Assertions\n"
                "- `!app.otherElements[\"vox.recording.indicator\"].exists` (`count == 0`)\n\n"
                "## Obsolete Test Manifest\n"
                "- `VoxPocketUITests.swift:151` — remove legacy banner assertion\n",
                encoding="utf-8",
            )
            passed_ack = subprocess.run(
                [sys.executable, str(goal_queue), "ack-spec", "--handoff-dir", str(handoff)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=True,
            )
            ack_payload = json.loads(passed_ack.stdout)
            self.assertTrue(ack_payload["ok"])
            self.assertEqual(ack_payload["skill_eval_summary"]["passed"], 1)

            # 3) Code phase catches instructional micro-copy clutter in worktree
            bad_swift = worktree / "BadView.swift"
            bad_swift.write_text('import SwiftUI\nstruct V: View { var body: some View { Text("点击任务置顶聚焦 · 标题与属性展示处直接点按修改") } }\n', encoding="utf-8")
            bad_code_eval = subprocess.run(
                [
                    sys.executable,
                    str(skill_contract),
                    "eval-target",
                    "--skills",
                    "auto",
                    "--phase",
                    "code",
                    "--handoff-dir",
                    str(handoff),
                    "--worktree",
                    str(worktree),
                    "--strict",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_code_eval.returncode, 1)
            bad_code_payload = json.loads(bad_code_eval.stdout)
            self.assertFalse(bad_code_payload["ok"])
            self.assertGreaterEqual(bad_code_payload["skill_eval_summary"]["caught"], 1)

            # 3b) Code phase catches expand-state mutation, header-interleaved insertion, and unclipped panel overlap via --skill alias
            bad_swift.write_text(
                "import SwiftUI\n"
                "struct V: View {\n"
                "    let isExpanded: Bool\n"
                "    var body: some View {\n"
                "        VStack {\n"
                "            unifiedTitleHeaderRow\n"
                "            if isExpanded { editableDescriptionBlock }\n"
                "            unifiedMetadataStatusPriorityTimestampRow\n"
                "            compactStatusCapsule(showLabel: isExpanded)\n"
                "            inlineTagTrayPanel.transition(.opacity.combined(with: .move(edge: .top)))\n"
                "        }\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            bad_expand_eval = subprocess.run(
                [
                    sys.executable,
                    str(skill_contract),
                    "eval-target",
                    "--skill",
                    "my-designer",
                    "--phase",
                    "code",
                    "--worktree",
                    str(worktree),
                    "--strict",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_expand_eval.returncode, 1)
            bad_expand_payload = json.loads(bad_expand_eval.stdout)
            self.assertFalse(bad_expand_payload["ok"])
            self.assertIn("my-designer:EV-016", bad_expand_payload["skill_eval_summary"]["executed_case_ids"])
            self.assertGreaterEqual(bad_expand_payload["skill_eval_summary"]["caught"], 1)
            for expected_rule in ("UI_EXPAND_STATE_MUTATION", "UI_HEADER_INTERLEAVED_INSERTION", "UI_UNCLIPPED_PANEL_OVERLAP"):
                self.assertIn(expected_rule, json.dumps(bad_expand_payload["failures"]))

            # 4) Clean Swift file passes and Checkpoint B (goal-supervisor.py telemetry --write) records skill_eval_summary
            bad_swift.write_text('import SwiftUI\nstruct V: View { var body: some View { Text("待办清单") } }\n', encoding="utf-8")
            telem_res = subprocess.run(
                [
                    sys.executable,
                    str(SUPERVISOR),
                    "telemetry",
                    "--handoff-dir",
                    str(handoff),
                    "--worktree",
                    str(worktree),
                    "--write",
                    "--json",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=True,
            )
            telem_payload = json.loads(telem_res.stdout)
            summary = telem_payload["skill_eval_summary"]
            self.assertIn("my-designer", summary["triggered_skills"])
            self.assertEqual(summary["cases_run"], 4)
            self.assertEqual(summary["passed"], 4)
            self.assertEqual(summary["caught"], 0)
            self.assertTrue((handoff / "receipts" / "skill-eval-report.json").is_file())
            self.assertTrue((handoff / "receipts" / "contract-telemetry.json").is_file())

    def test_command_permissions_use_closed_world_option_and_operand_grammars(self):
        supervisor = load_supervisor()
        allowed = (
            "./scripts/verify --fast --quiet", "scripts/verify --all --json",
            "pwd", "whoami", "uname -a -s -m", "date -u", "which git python3",
            "echo ready", "ls -la scripts", "cat -n scripts/verify", "head -n 10 scripts/verify",
            "tail -20 scripts/verify", "wc -lc scripts/verify", "shasum -a 256 scripts/verify", "stat scripts/verify",
            "git --no-pager -P --no-optional-locks status -sb --porcelain=v2 --untracked-files=all -- scripts",
            "git diff --stat --no-ext-diff --no-textconv HEAD~1..HEAD",
            "git diff --cached --name-status main...HEAD -- scripts",
            "git log --oneline --graph --decorate -n 10 HEAD",
            "git show --stat --no-patch --max-count=5 HEAD~1",
            "git rev-parse --abbrev-ref HEAD", "git rev-parse --verify 'HEAD@{upstream}'",
            "git merge-base main feature/test", "git branch --list -a -vv", "git worktree list --porcelain",
            "git remote", "git remote --verbose", "git tag --list",
            "gh pr view 123 --json title,body --jq .title --repo owner/repo",
            "gh pr list --limit 5 --state open", "gh pr status", "gh pr checks 123",
            "gh run view 123", "gh run list -L 5", "gh issue view 123", "gh issue list -s open",
            "herdr agent list --json", "herdr agent get writer-r1", "herdr agent read writer-r1 --source recent-unwrapped --lines 40",
            "herdr agent wait writer-r1 --timeout 1000", "herdr pane read w1:p1 --source visible",
            "herdr pane list", "herdr pane get w1:p1", "herdr workspace get w1", "herdr workspace list --json",
            "python3 --version", "python3 -m unittest -v scripts/test_verify_skills.py tests/example.py test_example.py",
            "python3 skills/skill-contract/scripts/skill_contract.py audit --strict --skill team-lead",
            "python3 skills/team-lead/scripts/feedback_guard.py pre-review-check --worktree . --brief README.md --receipt README.md",
            "swift test --parallel --filter MyTests --target Example --explicit-target-dependency-import-check error",
            "swift build --quiet --product Example --package-path /tmp/review-package",
            "swift test --package-path=/tmp/review-package",
        )
        denied = (
            "git ls-remote /tmp/review-repository", "git ls-files", "git describe", "git shortlog",
            "git -c core.pager=evil status", "git --config-env core.pager=EVIL status", "git --exec-path=/tmp status",
            "git --git-dir /tmp status", "git --work-tree /tmp status", "git -C /etc status", "git -C status",
            "git status --ignored", "git diff --unknown-flag", "git diff --output=/tmp/result",
            "git diff --ext-diff", "git diff /Library", "git diff -- /Library", "git diff ~",
            "git diff main..feature/branch", "git diff feature/branch...HEAD", "git show HEAD...", "git status ...",
            "git show --textconv", "git log --format=evil", "git log -n",
            "git log -n nope", "git log --max-count=bad", "git log --max-count=", "git log -n=2",
            "git rev-parse /tmp", "git rev-parse foo/../bar", "git merge-base --fork-point HEAD",
            "git branch", "git branch --list new-branch", "git worktree list --verbose", "git remote get-url origin", "git tag",
            "./scripts/verify --unknown", "pwd --help", "whoami --unknown", "uname --unknown", "date -f /tmp/input",
            "which --all", "which /tmp/helper", "echo ~/.ssh", "ls --color=always", "cat --unknown", "head --help",
            "head -n", "tail -c nope", "wc --files0-from=/tmp/files", "shasum -a 1 README.md", "stat -f %N README.md",
            "gh pr view --web", "gh pr view --unknown=value", "gh pr view --json", "gh repo delete example",
            "herdr agent get writer-r1 --unknown", "herdr pane list --unknown=value", "herdr workspace close w1",
            "herdr agent read writer-r1 --source external", "herdr agent wait writer-r1 --timeout nope",
            "python3 -c pass", "python3 -m unittest discover", "python3 -m unittest -s /tmp",
            "python3 -m unittest -t tests", "python3 -m unittest -p test_example.py", "python3 -m unittest -k Example",
            "python3 -m unittest scripts/../evil.py", "python3 -m unittest scripts_extra/test.py",
            "python3 skills/skill-contract/scripts/skill_contract.py audit --unknown",
            "python3 skills/skill-contract/scripts/skill_contract.py audit --skill --apply",
            "python3 skills/team-lead/scripts/goal-supervisor.py telemetry --write",
            "python3 skills/team-lead/scripts/goal-queue.py next-wave --mark-in-progress",
            "python3 skills/team-lead/scripts/feedback_guard.py pre-review-check --worktree /etc",
            "python3 skills/team-lead/scripts/feedback_guard.py pre-review-check --brief",
            "swift test -Xcc evil", "swift test -Xswiftc -Dfoo", "swift test --build-path /tmp/build",
            "swift test --scratch-path=/tmp/build", "swift test --unknown", "swift test --filter",
            "swift test --target ../escape", "swift test --explicit-target-dependency-import-check invalid",
            "swift test --package-path", "swift test --package-path=/etc", "cd /tmp && cat README.md",
        )
        for expected, commands in ((True, allowed), (False, denied)):
            for command in commands:
                with self.subTest(command=command, expected=expected):
                    result = supervisor.classify_blocked_prompt(f"Do you want to run this command?\n$ {command}\n1. Yes", str(ROOT))
                    self.assertEqual(result["would_accept"], expected, result)
        for command in ("./scripts/verify", "scripts/verify", "python3 -m unittest scripts/test_verify_skills.py",
                        "python3 skills/skill-contract/scripts/skill_contract.py audit", "swift test", "swift build"):
            with self.subTest(command=command, cwd="/etc"):
                self.assertFalse(supervisor._is_positively_authorized_command(command, "/etc"))
        self.assertTrue(supervisor._is_positively_authorized_command("swift test --package-path=/tmp/review-package", "/etc"))
        linux_home = Path("/home") / "runner"
        with self.subTest(home=linux_home), patch.object(supervisor.Path, "home", return_value=linux_home), patch.dict(
            supervisor.os.environ, {"HERDR_EXTRA_ADD_DIRS": ""}, clear=False
        ):
            self.assertIn(str(ROOT), supervisor._canonical_safe_roots())
            self.assertIn(supervisor.os.path.realpath(tempfile.gettempdir()), supervisor._canonical_safe_roots())
            self.assertTrue(supervisor.classify_blocked_prompt(
                "Do you want to run this command?\n$ ./scripts/verify --fast --quiet\n1. Yes", str(ROOT)
            )["would_accept"])
            with patch.object(supervisor.tempfile, "gettempdir", return_value="/etc"):
                self.assertNotIn(supervisor.os.path.realpath("/etc"), supervisor._canonical_safe_roots())
                self.assertFalse(supervisor._is_canonical_safe_path("/etc"))

    def test_path_permissions_preserve_exact_quoted_and_decoded_whitespace(self):
        supervisor = load_supervisor()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "review-link").mkdir()
            escaped = root / "review-link "
            escaped.symlink_to("/etc")
            safe = root / "safe folder "
            safe.mkdir()
            (root / "safe folder").symlink_to("/etc")
            for quote in ("'", '"', "`"):
                with self.subTest(quote=quote):
                    self.assertEqual(supervisor._unwrap_quoted_or_bare_path(f" {quote} {safe} {quote} "), f" {safe} ")
                    self.assertFalse(supervisor._is_canonical_safe_path(f"{quote}{escaped}{quote}"))
                    self.assertTrue(supervisor._is_canonical_safe_path(f"{quote}{safe}{quote}"))
                    self.assertEqual(supervisor.classify_blocked_prompt(f"Allow path access to {quote}{safe}{quote}?\n❯ 1. Yes")["tier"], "A")
            self.assertFalse(supervisor._is_canonical_safe_path(str(escaped), already_unquoted=True))
            self.assertTrue(supervisor._is_canonical_safe_path(str(safe), already_unquoted=True))
            self.assertFalse(supervisor._is_canonical_safe_path(str(safe)))
            for invalid in ("", " ", "''", '" "', '"/tmp/unclosed', "/tmp/a b", "/tmp/a\tb", r'"/tmp/a\\b"', '"/tmp/a"b"', "/tmp/a'b"):
                self.assertIsNone(supervisor._unwrap_quoted_or_bare_path(invalid), invalid)
            for command in (f'cat "{escaped}"', f'cat "{escaped.name}"', f'git diff -- "{escaped.name}"',
                            f'git -C "{escaped}" status', f'swift test --package-path="{escaped}"',
                            f'python3 skills/team-lead/scripts/feedback_guard.py pre-review-check --brief "{escaped}"'):
                self.assertFalse(supervisor._is_positively_authorized_command(command, str(root)), command)
            self.assertTrue(supervisor._is_positively_authorized_command(f'cat "{safe}"', str(root)))
            for command in ("./scripts/verify", "python3 -m unittest tests/example.py", "swift test"):
                self.assertFalse(supervisor._is_positively_authorized_command(command, str(escaped)), command)
                self.assertTrue(supervisor._is_positively_authorized_command(command, str(safe)), command)
            self.assertEqual(supervisor.agent_cwd({"cwd": str(escaped)}), str(escaped))
            self.assertEqual(supervisor.agent_cwd({"pane": {"cwd": str(escaped)}}), str(escaped))
            self.assertEqual(supervisor.classify_blocked_prompt("Confirm folder trust?\n1. Yes", str(escaped))["tier"], "B")
            self.assertEqual(supervisor.classify_blocked_prompt("Confirm folder trust?\n1. Yes", str(safe))["tier"], "A")
            self.assertFalse(supervisor._is_canonical_safe_path(f'"{escaped}" -> /etc'))

    def test_watch_auto_unblocks_tier_a_permission_prompts_and_continues(self):
        import datetime as dt
        import os

        supervisor = load_supervisor()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            goal = root / "allow-goal"
            goal.mkdir(parents=True)
            now_iso = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
            (goal / "ledger.md").write_text(
                f"# Goal: allow-goal\n- Owner: tianpei | 协调者 bot: flower\n"
                f"- TL: allow-goal-goal-tl-r1\n{now_iso} | EVT=START | id=E1\n",
                encoding="utf-8",
            )
            sent_keys: list[str] = []
            polls = [
                [
                    {"name": "allow-goal-goal-tl-r1", "agent_status": "working", "cwd": str(goal)},
                    {
                        "name": "allow-goal-writer-r1",
                        "agent_status": "blocked",
                        "cwd": str(goal),
                        "visible": "Allow path access to /Volumes/SSD/handoff/allow-goal?\n❯ 1. Yes\n  2. No",
                    },
                ],
                [
                    {
                        "name": "allow-goal-goal-tl-r1",
                        "agent_status": "blocked",
                        "cwd": str(goal),
                        "visible": "Tool: linear/get_issue\nDo you want to use this tool?\n❯ 1. Yes\n  2. No",
                    },
                    {"name": "allow-goal-writer-r1", "agent_status": "working", "cwd": str(goal)},
                ],
                [
                    {
                        "name": "allow-goal-goal-tl-r1",
                        "agent_status": "blocked",
                        "cwd": str(goal),
                        "visible": "Do you want to run this command?\n$ git -C /tmp/wt status -sb && python3 -m unittest scripts/test_verify_skills.py\n❯ 1. Yes",
                    },
                    {"name": "allow-goal-writer-r1", "agent_status": "working", "cwd": str(goal)},
                ],
                [
                    {"name": "allow-goal-goal-tl-r1", "agent_status": "done", "cwd": str(goal)},
                ],
            ]
            idx = {"n": 0}

            def fake_load_agents(_path):
                cur = polls[min(idx["n"], len(polls) - 1)]
                return cur

            def fake_send_enter(agent_name_val, *, dry_run=False):
                self.assertFalse(dry_run)
                sent_keys.append(agent_name_val)
                return True

            def advance_poll(_sec):
                idx["n"] += 1

            with patch.object(supervisor, "load_agents", side_effect=fake_load_agents), patch.object(
                supervisor, "send_unblock_enter", side_effect=fake_send_enter
            ), patch.object(supervisor.time, "sleep", side_effect=advance_poll):
                args = supervisor.argparse.Namespace(
                    handoff_dir=str(goal),
                    interval=1,
                    max_wait=30,
                    herdr_json=str(root / "agents.json"),
                    write_alerts=False,
                    mode=None,
                    auto_unblock=True,
                    dry_run=False,
                    json=True,
                )
                res = supervisor.watch(args)

            self.assertEqual(res["reason"], "TL_IDLE_OR_DONE")
            self.assertTrue(res["auto_unblocked"])
            self.assertEqual(res["unblock_action"], "send-keys enter")
            self.assertEqual(
                sent_keys,
                ["allow-goal-writer-r1", "allow-goal-goal-tl-r1", "allow-goal-goal-tl-r1"],
            )
            self.assertEqual(len(res["unblock_events"]), 3)

            # Verify CLI end-to-end execution against a mock herdr binary (`herdr agent send-keys <agent> enter`)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            herdr_log = root / "herdr-calls.jsonl"
            fake_herdr = bin_dir / "herdr"
            fake_herdr.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "args = sys.argv[1:]\n"
                "with open(os.environ['MOCK_HERDR_CALLS'], 'a', encoding='utf-8') as f:\n"
                "    f.write(json.dumps(args) + '\\n')\n"
                "if args[:2] == ['agent', 'list']:\n"
                "    sent = sum(1 for ln in open(os.environ['MOCK_HERDR_CALLS'], encoding='utf-8') if 'send-keys' in ln)\n"
                "    st = 'done' if sent >= 1 else 'blocked'\n"
                "    vis = '' if sent >= 1 else 'Allow path access to ~/Development/user-skills?\\n1. Yes'\n"
                "    print(json.dumps({'agents': [{'name': 'allow-goal-goal-tl-r1', 'agent_status': st, 'visible': vis}]}))\n"
                "    sys.exit(0)\n"
                "print('{}')\n",
                encoding="utf-8",
            )
            fake_herdr.chmod(0o755)
            cli_env = {
                **os.environ,
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "MOCK_HERDR_CALLS": str(herdr_log),
            }
            cli_watch = subprocess.run(
                [sys.executable, str(SUPERVISOR), "watch", "--handoff-dir", str(goal), "--interval", "1", "--max-wait", "5", "--auto-unblock", "--json"],
                env=cli_env,
                capture_output=True,
                text=True,
                check=True,
            )
            cli_payload = json.loads(cli_watch.stdout)
            self.assertEqual(cli_payload["reason"], "TL_IDLE_OR_DONE")
            self.assertTrue(cli_payload["auto_unblocked"])
            self.assertEqual(cli_payload["unblock_action"], "send-keys enter")
            calls = [json.loads(ln) for ln in herdr_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
            self.assertIn(["agent", "send-keys", "allow-goal-goal-tl-r1", "enter"], calls)

    def test_watch_dry_run_opt_out_and_tier_b_safety_guards(self):
        import datetime as dt
        import os

        supervisor = load_supervisor()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            goal = root / "guard-goal"
            goal.mkdir(parents=True)
            now_iso = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
            (goal / "ledger.md").write_text(
                f"# Goal: guard-goal\n- TL: guard-goal-goal-tl-r1\n"
                f"{now_iso} | EVT=START | id=E1\n",
                encoding="utf-8",
            )
            agents_path = root / "agents.json"
            agents_path.write_text(
                json.dumps({
                    "agents": [{
                        "name": "guard-goal-goal-tl-r1",
                        "agent_status": "blocked",
                        "cwd": str(goal),
                        "visible": "Allow path access to ~/Development/handoff?\n❯ 1. Yes",
                    }]
                }),
                encoding="utf-8",
            )

            # 1) --dry-run records auto_unblocked=True & unblock_action="send-keys enter" without calling herdr
            dry_res = subprocess.run(
                [sys.executable, str(SUPERVISOR), "watch", "--handoff-dir", str(goal), "--herdr-json", str(agents_path), "--dry-run", "--json"],
                capture_output=True, text=True, check=True,
            )
            dry_payload = json.loads(dry_res.stdout)
            self.assertTrue(dry_payload["auto_unblocked"])
            self.assertEqual(dry_payload["unblock_action"], "send-keys enter")
            self.assertNotEqual(dry_payload["anomalies"][0]["decision"], "observe (would accept)")

            # 2) --no-auto-unblock opts out and leaves auto_unblocked=False
            opt_out = subprocess.run(
                [sys.executable, str(SUPERVISOR), "watch", "--handoff-dir", str(goal), "--herdr-json", str(agents_path), "--no-auto-unblock", "--json"],
                capture_output=True, text=True, check=True,
            )
            opt_out_payload = json.loads(opt_out.stdout)
            self.assertEqual(opt_out_payload["reason"], "ANOMALY")
            self.assertFalse(opt_out_payload["auto_unblocked"])

            # 3) Explicit scan --mode observe stays strictly read-only
            obs_scan = subprocess.run(
                [sys.executable, str(SUPERVISOR), "scan", "--handoff-root", str(root), "--herdr-json", str(agents_path), "--mode", "observe", "--json"],
                capture_output=True, text=True, check=True,
            )
            obs_payload = json.loads(obs_scan.stdout)
            self.assertEqual(obs_payload["mode"], "observe")
            self.assertEqual(obs_payload["anomalies"][0]["decision"], "observe (would accept)")
            self.assertTrue(obs_payload["anomalies"][0]["would_accept"])

            # 4) Tier B destructive/sensitive/owner/F1/F2 prompts must NEVER auto-unblock (fail-closed)
            escape_symlink = goal / "symlink_to_etc"
            os.symlink("/etc", escape_symlink)
            (goal / "review-link").mkdir()
            spaced_escape_symlink = goal / "review-link "
            spaced_escape_symlink.symlink_to("/etc")
            for unsafe_prompt in (
                "Do you want to run this command?\n$ rm -rf /",
                "Do you want to run this command?\n$ rm -r /tmp/important-project",
                "Do you want to run this command?\n$ git -C /tmp/example reset --hard",
                "Do you want to run this command?\n$ ls && rm -r /tmp/x",
                "Do you want to run this command?\n$ python3 -m unittest /tmp/evil.py",
                "Do you want to run this command?\n$ git ls-remote --upload-pack='python3 /tmp/review-helper.py' /tmp/review-repository",
                "Do you want to run this command?\n$ git ls-remote --upload-pack 'python3 /tmp/review-helper.py' /tmp/review-repository",
                "Do you want to run this command?\n$ git -c core.pager=evil status",
                "Do you want to run this command?\n$ git diff --unknown-flag",
                "Do you want to run this command?\n$ swift test -Xswiftc -Dfoo",
                "Do you want to run this command?\n$ python3 -m unittest discover -s /tmp",
                "Do you want to run this command?\n$ swift test --package-path=/etc",
                f'Allow path access to "{spaced_escape_symlink}"?\n1. Yes',
                f'Do you want to run this command?\n$ cat "{spaced_escape_symlink}"\n1. Yes',
                "Do you want to run this command?\n❯ 1. Yes",
                "Do you want to run this command?",
                "Do you want to allow this?\n❯ 1. Yes\n  2. No",
                "Do you want to run this command?\n$ herdr server stop",
                "Allow path access to /?",
                "Allow path access",
                'Allow path access to "/Volumes/SSD/unclosed',
                "Allow path access to /tmp/sub/../../etc/passwd?",
                f"Allow path access to {escape_symlink}?",
                "Allow path access to ~/.ssh/id_ed25519?",
                "Which architecture option do you prefer for this Goal?",
            ):
                classified = supervisor.classify_blocked_prompt(unsafe_prompt, str(goal))
                self.assertEqual(classified["tier"], "B", unsafe_prompt)
                self.assertFalse(classified["would_accept"], unsafe_prompt)
                agents_path.write_text(
                    json.dumps({
                        "agents": [{
                            "name": "guard-goal-goal-tl-r1",
                            "agent_status": "blocked",
                            "cwd": str(goal),
                            "visible": unsafe_prompt,
                        }]
                    }),
                    encoding="utf-8",
                )
                with patch.object(supervisor, "send_unblock_enter") as mock_send:
                    args = supervisor.argparse.Namespace(
                        handoff_dir=str(goal), interval=1, max_wait=5, herdr_json=str(agents_path),
                        write_alerts=False, mode=None, auto_unblock=True, dry_run=False, json=True,
                    )
                    res = supervisor.watch(args)
                    mock_send.assert_not_called()
                self.assertEqual(res["reason"], "ANOMALY", unsafe_prompt)
                self.assertFalse(res["auto_unblocked"], unsafe_prompt)
                self.assertFalse(res["anomalies"][0]["would_accept"], unsafe_prompt)

            # 4b) F1 & F2 positive verification: canonical safe paths (including spaces) and safe commands auto-unblock
            spaced_safe_dir = goal / "Safe Subdir"
            spaced_safe_dir.mkdir()
            for safe_prompt in (
                "Allow path access to /Volumes/SSD/Development/foo?\n❯ 1. Yes",
                f'Allow path access to "{spaced_safe_dir}"?\n❯ 1. Yes',
                "Do you want to run this command?\n$ python3 -m unittest scripts/test_verify_skills.py\n❯ 1. Yes",
                "Do you want to run this command?\n$ git -C /tmp/wt status -sb\n❯ 1. Yes",
            ):
                cls = supervisor.classify_blocked_prompt(safe_prompt, str(goal))
                self.assertTrue(cls["would_accept"], f"{safe_prompt} -> {cls}")
                self.assertEqual(cls["tier"], "A", safe_prompt)

            # 5) Identical prompt staying blocked across polls sends enter only once then surfaces ANOMALY
            agents_path.write_text(
                json.dumps({
                    "agents": [{
                        "name": "guard-goal-goal-tl-r1",
                        "agent_status": "blocked",
                        "cwd": str(goal),
                        "visible": "Allow path access to ~/Development/handoff?\n❯ 1. Yes",
                    }]
                }),
                encoding="utf-8",
            )
            with patch.object(supervisor, "send_unblock_enter", return_value=True) as mock_send, patch.object(
                supervisor.time, "sleep", return_value=None
            ):
                args = supervisor.argparse.Namespace(
                    handoff_dir=str(goal), interval=1, max_wait=30, herdr_json=str(agents_path),
                    write_alerts=False, mode=None, auto_unblock=True, dry_run=False, json=True,
                )
                stuck_res = supervisor.watch(args)
            self.assertEqual(mock_send.call_count, 1)
            self.assertEqual(stuck_res["reason"], "ANOMALY")
            self.assertTrue(stuck_res["anomalies"][0]["unblock_attempted"])


if __name__ == "__main__":
    unittest.main()
